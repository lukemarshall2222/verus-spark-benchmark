package Overload
  with SPARK_Mode
is
   function F (X : Integer) return Integer
   is (X);
   function F (X : Boolean) return Boolean
   is (X);
end Overload;

