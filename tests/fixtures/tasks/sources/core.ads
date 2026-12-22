package Core with SPARK_Mode is
   function Identity (X : Integer) return Integer
     with Post => Identity'Result = X;
   function Impossible return Integer
     with Post => Impossible'Result = 1;
end Core;
